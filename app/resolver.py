"""RouteResolver：功能代码 → 有序模型链 + 参数上限，带 Redis 缓存与截断记录。

调用方只需要 ``resolve(feature_code, max_tokens=..., temperature=..., stream=...)``：

* 未注册 → ``GatewayError("FEATURE_NOT_REGISTERED")``
* 已注册但 enabled=false → ``GatewayError("FEATURE_DISABLED")``
* 首选/备用模型命中不了可用厂商时继续往后找，全部不可用才算 ``NO_AVAILABLE_MODEL``
* max_tokens / temperature 超上限即截断，并在 ``x_gw.clamped`` / ``x_gw.clamped_fields`` 记录
* 结果写缓存 ``gw:route:{feature_code}``，TTL 60s；路由更新时调用方必须 ``invalidate``
"""
from __future__ import annotations

from typing import Any

from app.cache import RouteCache
from app.schemas import ModelCandidate, ResolveResult, XGw

CACHE_TTL_SECONDS = 60


class GatewayError(Exception):
    """带稳定错误码的业务异常，API 层直接映射到响应。"""

    STATUS = {
        "FEATURE_NOT_REGISTERED": 404,
        "FEATURE_DISABLED": 403,
        "NO_AVAILABLE_MODEL": 503,
        "STREAMING_NOT_ALLOWED": 400,
    }

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}

    @property
    def status_code(self) -> int:
        return self.STATUS.get(self.code, 500)


class RouteResolver:
    def __init__(self, repository, cache: RouteCache, ttl: int = CACHE_TTL_SECONDS) -> None:
        self._repo = repository
        self._cache = cache
        self._ttl = ttl

    # ---- 缓存 -------------------------------------------------------------
    def _load(self, feature_code: str) -> tuple[dict[str, Any], bool]:
        cached = self._cache.get(feature_code)
        if cached is not None:
            return cached, True
        doc = self._repo.load_route_doc(feature_code)
        if doc is None:
            raise GatewayError(
                "FEATURE_NOT_REGISTERED",
                "功能代码未注册：%s" % feature_code,
                {"feature_code": feature_code},
            )
        self._cache.set(feature_code, doc, self._ttl)
        return doc, False

    def invalidate(self, feature_code: str) -> bool:
        return self._cache.invalidate(feature_code)

    # ---- 解析 -------------------------------------------------------------
    def resolve(
        self,
        feature_code: str,
        max_tokens: int | None = None,
        temperature: float | None = None,
        stream: bool = False,
    ) -> ResolveResult:
        doc, cache_hit = self._load(feature_code)

        if not doc.get("enabled", True):
            raise GatewayError(
                "FEATURE_DISABLED",
                "功能已禁用：%s" % feature_code,
                {"feature_code": feature_code},
            )

        if stream and not doc.get("allow_streaming", False):
            raise GatewayError(
                "STREAMING_NOT_ALLOWED",
                "该功能未开放流式输出：%s" % feature_code,
                {"feature_code": feature_code},
            )

        chain = [doc["primary_model"], *doc.get("fallback_models", [])]
        states = self._repo.model_states(chain)

        models: list[ModelCandidate] = []
        skipped: list[dict[str, str]] = []
        seen: set[str] = set()
        for code in chain:
            if code in seen:
                continue
            seen.add(code)
            state = states.get(code, {})
            if not state.get("known", False):
                skipped.append({"model": code, "reason": "model_not_in_catalog"})
                continue
            if not state.get("model_enabled", False):
                skipped.append({"model": code, "reason": "model_disabled"})
                continue
            if not state.get("provider_enabled", False):
                skipped.append({"model": code, "reason": "provider_disabled"})
                continue
            models.append(ModelCandidate(model=code, provider=state.get("provider")))

        if not models:
            raise GatewayError(
                "NO_AVAILABLE_MODEL",
                "该功能配置的模型均不可用：%s" % feature_code,
                {"feature_code": feature_code, "skipped": skipped},
            )

        x_gw = XGw(
            skipped_models=skipped,
            cache_hit=cache_hit,
            route_version=doc.get("version"),
        )

        effective_tokens, clamped_tokens = self._clamp(
            max_tokens, int(doc["max_tokens_cap"]), "max_tokens"
        )
        effective_temp, clamped_temp = self._clamp(
            temperature, float(doc["temperature_max"]), "temperature"
        )

        x_gw.requested = {"max_tokens": max_tokens, "temperature": temperature}
        x_gw.effective = {"max_tokens": effective_tokens, "temperature": effective_temp}
        x_gw.clamped_fields = [f for f, hit in (("max_tokens", clamped_tokens), ("temperature", clamped_temp)) if hit]
        x_gw.clamped = bool(x_gw.clamped_fields)

        return ResolveResult(
            feature_code=feature_code,
            models=models,
            timeout_ms=int(doc["timeout_ms"]),
            max_retries=int(doc["max_retries"]),
            max_tokens=effective_tokens,
            temperature=effective_temp,
            allow_streaming=bool(doc["allow_streaming"]),
            schema_id=doc.get("schema_id"),
            x_gw=x_gw,
        )

    @staticmethod
    def _clamp(requested, cap, field: str) -> tuple[Any, bool]:
        """超上限就截到上限；未给值则原样返回 None（不主动填值，避免改变调用方语义）。"""
        if requested is None:
            return None, False
        if isinstance(cap, float):
            if float(requested) > cap:
                return cap, True
            return float(requested), False
        if int(requested) > int(cap):
            return int(cap), True
        return int(requested), False
