"""A dump of the house database restores (V094, 1.5.1).

pg_restore runs with an empty search_path, so a function that a generated
column, an index or a default calls must name every function of ours it
calls with its schema. V058's library_search_credits didn't, and from V058
on no pg_dump of a house could be restored: not a backup, and not the
update's own dump, which scripts/linux/apply-update.sh restores
(``restore_into``: pg_restore --single-transaction --exit-on-error into a
fresh database) when an update rolls back.

* Every function the migrations define names the other migration functions
  it calls with ``public.`` (no database needed).
* The fully migrated test database, dumped with pg_dump -Fc and restored
  the way apply-update.sh restores it, into a fresh database beside it, by
  the Postgres server's own tools (``docker exec``). Skipped without a
  container: the lane's ``domovoi-test-pg`` locally, CI's service
  container by its published port.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from domovoi.tests.conftest import requires_db

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"
_FUNCTION = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+(?:public\.)?([a-z_][a-z0-9_]*)\s*\(.*?\$\$(.*?)\$\$",
    re.IGNORECASE | re.DOTALL,
)


def _version(path: Path) -> int:
    return int(path.name[1:].split("__", 1)[0])


def _functions() -> dict[str, tuple[str, str]]:
    """Each function the migrations define, by its LAST definition:
    ``{name: (migration file, body)}``."""
    last: dict[str, tuple[str, str]] = {}
    for path in sorted(MIGRATIONS.glob("V*__*.sql"), key=_version):
        for m in _FUNCTION.finditer(path.read_text(encoding="utf-8")):
            last[m.group(1).lower()] = (path.name, m.group(2))
    return last


def test_migration_functions_name_each_other_with_their_schema() -> None:
    funcs = _functions()
    assert {"library_search_norm", "library_search_credits"} <= set(funcs), sorted(funcs)
    unqualified = [
        f"{file}: {name}() calls {other}() without its schema"
        for name, (file, body) in funcs.items()
        for other in funcs
        if other != name and re.search(rf"(?<![\w.]){other}\s*\(", body, re.IGNORECASE)
    ]
    assert not unqualified, (
        "pg_restore runs with an empty search_path: write public.<name>(...) "
        f"in a new migration ({unqualified})"
    )
    assert funcs["library_search_credits"][0].startswith("V094__")


# ─── the round trip ──────────────────────────────────────────────────────


def _docker() -> str | None:
    return shutil.which("docker")


def _running(docker: str, name: str) -> bool:
    if not name:
        return False
    r = subprocess.run([docker, "inspect", "-f", "{{.State.Running}}", name],
                       capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() == "true"


def _container(docker: str, port: int) -> str | None:
    """The Postgres container serving the test database: the one named by
    DOMOVOI_TEST_PG_CONTAINER, else the running container publishing the
    database's port (the lane's domovoi-test-pg, scripts/dev/test-db's RAM
    database, CI's service container)."""
    name = os.environ.get("DOMOVOI_TEST_PG_CONTAINER", "")
    if _running(docker, name):
        return name
    r = subprocess.run([docker, "ps", "--filter", f"publish={port}", "--format", "{{.Names}}"],
                       capture_output=True, text=True)
    names = [n for n in r.stdout.split() if n]
    return names[0] if r.returncode == 0 and len(names) == 1 else None


def _psql(docker: str, container: str, user: str, db: str, sql: str) -> str:
    r = subprocess.run(
        [docker, "exec", container, "psql", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", db, "-tAc", sql],
        capture_output=True, text=True,
    )
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@requires_db
def test_the_migrated_database_dumps_and_restores_like_a_rollback() -> None:
    from sqlalchemy.engine import make_url

    url = make_url(os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or "")
    if url.host not in ("127.0.0.1", "localhost") or "test" not in (url.database or ""):
        pytest.skip("only against a local test database")
    docker = _docker()
    if not docker:
        pytest.skip("no docker to run the server's own pg_dump and pg_restore")
    container = _container(docker, url.port or 5432)
    if not container:
        pytest.skip("no Postgres container found for the test database")
    user, db = url.username or "domovoi", url.database
    assert _psql(docker, container, user, db,
                 "SELECT count(*) FROM pg_proc WHERE proname = 'library_search_credits'") == "1"

    dump = subprocess.run([docker, "exec", container, "pg_dump", "-Fc", "-U", user, db],
                          capture_output=True)
    assert dump.returncode == 0 and dump.stdout, dump.stderr.decode(errors="replace")[-2000:]
    fresh = f"{db[:40]}_rt_{uuid.uuid4().hex[:8]}"
    _psql(docker, container, user, "postgres", f'CREATE DATABASE "{fresh}"')
    try:
        # scripts/linux/apply-update.sh restore_into, flag for flag.
        r = subprocess.run(
            [docker, "exec", "-i", container, "pg_restore", "-U", user, "-d", fresh,
             "--single-transaction", "--exit-on-error"],
            input=dump.stdout, capture_output=True,
        )
        assert r.returncode == 0, r.stderr.decode(errors="replace")[-2000:]
        # The generated column computes in the restored database too.
        got = _psql(docker, container, user, fresh,
                    "SELECT public.library_search_credits(ARRAY['Beyoncé', 'Sigur Rós'])")
        assert got == "beyonce sigur ros"
    finally:
        _psql(docker, container, user, "postgres", f'DROP DATABASE IF EXISTS "{fresh}" WITH (FORCE)')
