"""测试夹具：真实 PostgreSQL 16 + 真实 Redis（不 mock 数据库、不 mock 缓存）。

* 会话开始建一个临时库并跑 alembic upgrade head，结束时删库。
* 每个用例 TRUNCATE 四张表，保证互不干扰。
* Redis 用 db 0，只清理 ``gw:route:*`` 前缀，不动容器里其他键。
"""
from __future__ import annotations

import os
import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
def _env(name: str, default: str) -> str:
    """空字符串按"未设置"处理（shell 里 `export A=1 B=$A` 会先展开再赋值，很容易踩到）。"""
    value = os.environ.get(name)
    return value if value else default


BASE_DATABASE_URL = _env(
    "GW_TEST_ADMIN_URL", "postgresql+psycopg://postgres:postgres@127.0.0.1:5435/gwroute"
)
BASE_REDIS_URL = _env("GW_TEST_REDIS_URL", "redis://127.0.0.1:6382/0")


def alembic_config(database_url: str) -> Config:
    cfg = Config(os.path.join(REPO_ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(REPO_ROOT, "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _admin_engine():
    url = make_url(BASE_DATABASE_URL).set(database="postgres")
    return create_engine(url, isolation_level="AUTOCOMMIT", future=True)


def _create_temp_db() -> tuple[str, str]:
    name = "gw_test_%s" % uuid.uuid4().hex[:10]
    eng = _admin_engine()
    with eng.connect() as conn:
        conn.execute(text('CREATE DATABASE "%s"' % name))
    eng.dispose()
    url = make_url(BASE_DATABASE_URL).set(database=name).render_as_string(hide_password=False)
    return name, url


def _drop_db(name: str) -> None:
    eng = _admin_engine()
    with eng.connect() as conn:
        conn.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
    eng.dispose()


# ---- 模块级：先建库、跑迁移、把环境变量指向测试库，之后 app.* 才被导入 ----
_DB_NAME, _DB_URL = _create_temp_db()
os.environ["DATABASE_URL"] = _DB_URL
os.environ.setdefault("REDIS_URL", BASE_REDIS_URL)

from app import models  # noqa: E402,F401  （确保 metadata 已加载）
from app.cache import RedisRouteCache, build_redis_client  # noqa: E402

command.upgrade(alembic_config(_DB_URL), "head")

_engine = create_engine(_DB_URL, pool_pre_ping=True, future=True)
_SessionFactory = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)


def pytest_sessionfinish(session, exitstatus):  # noqa: ANN001
    _engine.dispose()
    _drop_db(_DB_NAME)


@pytest.fixture()
def db() -> Session:
    sess = _SessionFactory()
    try:
        sess.execute(
            text(
                "TRUNCATE gw_route_audits, gw_feature_routes, gw_models, gw_providers "
                "RESTART IDENTITY CASCADE"
            )
        )
        sess.commit()
        yield sess
    finally:
        sess.rollback()
        sess.close()


@pytest.fixture()
def redis_cache() -> RedisRouteCache:
    client = build_redis_client(BASE_REDIS_URL)
    client.flushdb()
    return RedisRouteCache(client)


@pytest.fixture()
def repo(db: Session):
    from app.repository import RouteRepository

    return RouteRepository(db)


@pytest.fixture()
def seeded(db: Session) -> dict:
    """两家厂商：acme 启用、beta 禁用；三个模型；一条启用路由 + 一条禁用路由。"""
    from app.models import GwFeatureRoute, GwModel, GwProvider

    db.add_all(
        [
            GwProvider(code="acme", display_name="Acme 云（虚构）", enabled=True),
            GwProvider(code="beta", display_name="Beta 智算（虚构）", enabled=False),
        ]
    )
    db.add_all(
        [
            GwModel(code="acme:chat-pro", provider_code="acme", display_name="Acme Chat Pro"),
            GwModel(code="acme:chat-lite", provider_code="acme", display_name="Acme Chat Lite"),
            GwModel(code="beta:big-1", provider_code="beta", display_name="Beta Big 1"),
        ]
    )
    db.add_all(
        [
            GwFeatureRoute(
                feature_code="ops.event_plan",
                enabled=True,
                primary_model="acme:chat-pro",
                fallback_models=["beta:big-1", "acme:chat-lite"],
                timeout_ms=20000,
                max_retries=2,
                max_tokens_cap=1024,
                temperature_max=0.8,
                allow_streaming=True,
                schema_id="schema.event_plan.v1",
            ),
            GwFeatureRoute(
                feature_code="ops.channel_copy",
                enabled=False,
                primary_model="acme:chat-lite",
                fallback_models=[],
                max_tokens_cap=512,
            ),
        ]
    )
    db.commit()
    return {"org_id": uuid.uuid4()}


@pytest.fixture()
def client(db: Session, redis_cache):
    from fastapi.testclient import TestClient

    from app.db import get_db
    from app.main import app, get_cache

    def _override_db():
        yield db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_cache] = lambda: redis_cache
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()
