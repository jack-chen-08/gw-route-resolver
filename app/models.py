"""模型网关的路由表：厂商、模型目录、功能路由、审计。

设计取舍：
* gw_feature_routes 以 feature_code 为主键 —— 一个功能只允许一条有效路由，避免"多行取哪条"的歧义。
* 模型编码统一写成 ``provider:model``（如 ``acme:chat-pro``），解析时按冒号前半段反查厂商是否被禁用。
* 审计表只追加，不更新不删除；old_value / new_value 存整行快照（JSONB），便于事后 diff。
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AuditMixin:
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GwProvider(Base):
    """模型厂商。enabled=false 时，该厂商下所有模型在解析阶段被跳过。"""

    __tablename__ = "gw_providers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GwModel(Base):
    """模型目录。code 形如 ``acme:chat-pro``，provider_code 决定厂商级开关。"""

    __tablename__ = "gw_models"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    provider_code: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_gw_models_provider_code", "provider_code"),)


class GwFeatureRoute(Base):
    """功能代码 → 模型路由。feature_code 即主键。"""

    __tablename__ = "gw_feature_routes"

    feature_code: Mapped[str] = mapped_column(String(128), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    primary_model: Mapped[str] = mapped_column(String(128), nullable=False)
    fallback_models: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("30000"))
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    max_tokens_cap: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("4096"))
    temperature_max: Mapped[float] = mapped_column(
        Numeric(3, 2), nullable=False, server_default=text("1.00")
    )
    allow_streaming: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    schema_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    org_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    site_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("timeout_ms BETWEEN 100 AND 120000", name="ck_gw_routes_timeout_ms"),
        CheckConstraint("max_retries BETWEEN 0 AND 5", name="ck_gw_routes_max_retries"),
        CheckConstraint("max_tokens_cap BETWEEN 1 AND 200000", name="ck_gw_routes_max_tokens_cap"),
        CheckConstraint(
            "temperature_max >= 0 AND temperature_max <= 2", name="ck_gw_routes_temperature_max"
        ),
        CheckConstraint("length(primary_model) > 0", name="ck_gw_routes_primary_not_empty"),
        Index("ix_gw_routes_enabled", "enabled"),
    )


class GwRouteAudit(Base):
    """路由变更审计：只追加。每次 PUT 一行，含旧值、新值、操作人与角色。"""

    __tablename__ = "gw_route_audits"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    feature_code: Mapped[str] = mapped_column(
        String(128), ForeignKey("gw_feature_routes.feature_code", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    old_value: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    operator_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    operator_role: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("action IN ('create','update','delete')", name="ck_gw_audits_action"),
        Index("ix_gw_audits_feature_created", "feature_code", "created_at"),
    )
