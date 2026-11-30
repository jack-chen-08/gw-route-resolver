"""在临时空库上跑迁移全循环：upgrade head -> check -> downgrade -1 -> upgrade head。"""
from __future__ import annotations

import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://postgres:postgres@127.0.0.1:5435/gwroute"
)


def cfg(url: str) -> Config:
    c = Config(os.path.join(ROOT, "alembic.ini"))
    c.set_main_option("script_location", os.path.join(ROOT, "alembic"))
    c.set_main_option("sqlalchemy.url", url)
    return c


def admin_engine():
    return create_engine(
        make_url(BASE).set(database="postgres"), isolation_level="AUTOCOMMIT", future=True
    )


def snapshot(url: str) -> str:
    engine = create_engine(url, future=True)
    try:
        tables = sorted(inspect(engine).get_table_names())
        with engine.connect() as conn:
            ver = None
            if "alembic_version" in tables:
                ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        return "  tables = %s\n  alembic_version = %s" % (tables, ver)
    finally:
        engine.dispose()


def main() -> int:
    name = "gw_cycle_%s" % uuid.uuid4().hex[:8]
    eng = admin_engine()
    with eng.connect() as conn:
        conn.execute(text('CREATE DATABASE "%s"' % name))
    eng.dispose()
    url = make_url(BASE).set(database=name).render_as_string(hide_password=False)
    c = cfg(url)
    print("临时库: %s" % name)
    try:
        print("\n[1] 迁移前（空库）")
        print(snapshot(url))

        print("\n[2] alembic upgrade head")
        command.upgrade(c, "head")
        print(snapshot(url))

        print("\n[3] alembic check（零漂移）")
        command.check(c)
        print("  No new upgrade operations detected.")

        print("\n[4] alembic downgrade -1")
        command.downgrade(c, "-1")
        print(snapshot(url))

        print("\n[5] alembic upgrade head（再升级，验证可循环）")
        command.upgrade(c, "head")
        print(snapshot(url))

        print("\n[6] alembic current")
        command.current(c)
        print("\nRESULT: PASS")
        return 0
    finally:
        eng = admin_engine()
        with eng.connect() as conn:
            conn.execute(text('DROP DATABASE IF EXISTS "%s" WITH (FORCE)' % name))
        eng.dispose()
        print("\n临时库已删除: %s" % name)


if __name__ == "__main__":
    raise SystemExit(main())
