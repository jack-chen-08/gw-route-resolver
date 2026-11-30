"""取证脚本：把可复核的原始输出写到 EVIDENCE/。

产出：
  pytest_run1..3.txt   pytest -q 三次连跑
  pytest_verbose.txt   用例级清单（AC 对名用）
  alembic_cycle.txt    空库 upgrade -> check -> downgrade -> upgrade
  api_demo.txt         HTTP 层 PUT/RBAC/缓存失效/截断/审计 全流程
  env.txt              版本戳
  summary.txt          sha256 清单
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EV = os.path.join(ROOT, "EVIDENCE")
PY = os.path.join(ROOT, ".venv", "bin", "python")
PYTEST = os.path.join(ROOT, ".venv", "bin", "pytest")
ENV = dict(os.environ, PYTHONPATH=ROOT)


def stamp() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def write(name: str, text: str) -> None:
    with open(os.path.join(EV, name), "w", encoding="utf-8") as fh:
        fh.write(text)
    print("[evidence] %s (%d bytes)" % (name, len(text.encode())))


def run(cmd: list[str]) -> tuple[int, str]:
    p = subprocess.run(cmd, cwd=ROOT, env=ENV, capture_output=True, text=True)
    return p.returncode, p.stdout + ("\n[stderr]\n" + p.stderr if p.stderr.strip() else "")


def main() -> int:
    os.makedirs(EV, exist_ok=True)
    ok = True

    rc, out = run(
        [
            PY,
            "-c",
            "import sys, sqlalchemy, alembic, psycopg, fastapi, pydantic, redis\n"
            "print('python', sys.version.split()[0])\n"
            "print('sqlalchemy', sqlalchemy.__version__)\n"
            "print('alembic', alembic.__version__)\n"
            "print('psycopg', psycopg.__version__)\n"
            "print('fastapi', fastapi.__version__)\n"
            "print('pydantic', pydantic.VERSION)\n"
            "print('redis', redis.__version__)",
        ]
    )
    rc_pg, pg = run(
        [
            PY,
            "-c",
            "import os, psycopg\n"
            "c = psycopg.connect(os.environ['DATABASE_URL'].replace('postgresql+psycopg://', 'postgresql://'))\n"
            "print(c.execute('select version()').fetchone()[0])\n"
            "print('redis:', os.environ.get('REDIS_URL', ''))\n"
            "import redis\n"
            "print('redis ping:', redis.Redis.from_url(os.environ['REDIS_URL']).ping())",
        ]
    )
    write("env.txt", "采集时间: %s\n\n%s\n%s\n" % (stamp(), out, pg))
    ok = ok and rc == 0 and rc_pg == 0

    for i in (1, 2, 3):
        rc, out = run([PYTEST, "-q"])
        write("pytest_run%d.txt" % i, "采集时间: %s\n命令: .venv/bin/pytest -q\n退出码: %d\n\n%s" % (stamp(), rc, out))
        ok = ok and rc == 0

    rc, out = run([PYTEST, "-v", "--no-header", "-p", "no:cacheprovider"])
    write("pytest_verbose.txt", "采集时间: %s\n命令: .venv/bin/pytest -v --no-header\n退出码: %d\n\n%s" % (stamp(), rc, out))
    ok = ok and rc == 0

    rc, out = run([PY, os.path.join(ROOT, "scripts", "alembic_cycle.py")])
    write("alembic_cycle.txt", "采集时间: %s\n命令: .venv/bin/python scripts/alembic_cycle.py\n退出码: %d\n\n%s" % (stamp(), rc, out))
    ok = ok and rc == 0

    rc, out = run([PY, os.path.join(ROOT, "scripts", "demo_api.py")])
    write("api_demo.txt", "采集时间: %s\n命令: .venv/bin/python scripts/demo_api.py\n退出码: %d\n\n%s" % (stamp(), rc, out))
    ok = ok and rc == 0

    lines = []
    for name in sorted(os.listdir(EV)):
        if name.endswith(".txt") and name != "summary.txt":
            with open(os.path.join(EV, name), "rb") as fh:
                lines.append("%s  %s" % (hashlib.sha256(fh.read()).hexdigest(), name))
    write("summary.txt", "采集时间: %s\n结果: %s\n\nsha256 清单:\n%s\n" % (stamp(), "PASS" if ok else "FAIL", "\n".join(lines)))
    print("\nRESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
