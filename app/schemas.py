"""请求/响应模型。字段名与需求书一致（feature_code / max_tokens_cap / x_gw）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RouteUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    primary_model: str = Field(min_length=1, max_length=128)
    fallback_models: list[str] = Field(default_factory=list, max_length=5)
    timeout_ms: int = Field(default=30000, ge=100, le=120000)
    max_retries: int = Field(default=1, ge=0, le=5)
    max_tokens_cap: int = Field(default=4096, ge=1, le=200000)
    temperature_max: float = Field(default=1.0, ge=0.0, le=2.0)
    allow_streaming: bool = False
    schema_id: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=500)

    @field_validator("fallback_models")
    @classmethod
    def _dedupe_fallbacks(cls, v: list[str]) -> list[str]:
        seen: list[str] = []
        for item in v:
            code = item.strip()
            if not code:
                raise ValueError("备用模型编码不能为空")
            if code not in seen:
                seen.append(code)
        return seen

    @field_validator("primary_model")
    @classmethod
    def _model_shape(cls, v: str) -> str:
        v = v.strip()
        if ":" not in v:
            raise ValueError("模型编码必须形如 provider:model")
        return v


class RouteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    feature_code: str
    enabled: bool
    primary_model: str
    fallback_models: list[str]
    timeout_ms: int
    max_retries: int
    max_tokens_cap: int
    temperature_max: float
    allow_streaming: bool
    schema_id: str | None = None
    version: int
    updated_at: datetime | None = None


class RouteListOut(BaseModel):
    items: list[RouteOut]
    total: int


class ResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    feature_code: str = Field(min_length=1, max_length=128)
    max_tokens: int | None = Field(default=None, ge=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    stream: bool = False


class ModelCandidate(BaseModel):
    model: str
    provider: str | None = None


class XGw(BaseModel):
    """网关附加信息容器：是否发生截断、截断了哪些字段、跳过了哪些模型。"""

    clamped: bool = False
    clamped_fields: list[str] = Field(default_factory=list)
    requested: dict[str, Any] = Field(default_factory=dict)
    effective: dict[str, Any] = Field(default_factory=dict)
    skipped_models: list[dict[str, str]] = Field(default_factory=list)
    cache_hit: bool = False
    route_version: int | None = None


class ResolveResult(BaseModel):
    feature_code: str
    models: list[ModelCandidate]
    timeout_ms: int
    max_retries: int
    max_tokens: int | None = None
    temperature: float | None = None
    allow_streaming: bool
    schema_id: str | None = None
    x_gw: XGw = Field(default_factory=XGw)


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    feature_code: str
    action: str
    old_value: dict | None = None
    new_value: dict | None = None
    operator_id: str | None = None
    operator_role: str | None = None
    reason: str | None = None
    created_at: datetime | None = None


class ErrorBody(BaseModel):
    code: Literal[
        "FEATURE_NOT_REGISTERED",
        "FEATURE_DISABLED",
        "NO_AVAILABLE_MODEL",
        "STREAMING_NOT_ALLOWED",
        "FORBIDDEN",
    ]
    message: str
    detail: dict[str, Any] = Field(default_factory=dict)
