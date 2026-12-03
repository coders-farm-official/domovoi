"""The house database, dumped and restored for a whole-house backup.

Every host kind runs Postgres as the compose service ``domovoi-postgres``
(Linux; the private WSL distro of the Windows install; the Mac's Linux
VM), and the core already drives Docker's CLI, so a dump is
``docker exec <container> pg_dump -Fc`` (the server's own pg_dump, so
the versions always match). ``DOMOVOI_PG_CONTAINER`` names another
container (the update script reads the same variable). Where no such
container runs, a ``pg_dump`` on PATH dials DATABASE_URL, the password
handed over in the environment, never in argv.

A restore never writes into the live database: ``pg_restore
--single-transaction --exit-on-error`` into ``<db>_restore_<ts>``, then
the live one is renamed to ``<db>_before_restore_<ts>`` and the restored
one takes its name (the pattern scripts/linux/apply-update.sh uses for a
failed update). Only the newest ``before_restore`` copy is kept.

The database name, user and port come from DATABASE_URL; names are
checked to be plain identifiers before they go into SQL.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}\Z")
DEFAULT_CONTAINER = "domovoi-postgres"


class PgError(Exception):
    """A dump or restore step that failed; the message is plain words."""


@dataclass(frozen=True)
class Target:
    user: str
    password: str
    host: str
    port: int
    db: str

    @classmethod
    def from_url(cls, url: str) -> "Target":
        u = urlsplit(url.replace("postgresql+asyncpg://", "postgresql://", 1))
        db = unquote(u.path.lstrip("/"))
        user = unquote(u.username or "domovoi")
        if not _IDENT.match(db) or not _IDENT.match(user):
            raise PgError("the database name in DATABASE_URL isn't one a backup can use")
        return cls(user=user, password=unquote(u.password or ""), host=u.hostname or "127.0.0.1",
                   port=u.port or 5432, db=db)

    def dsn(self, db: str | None = None) -> str:
        from urllib.parse import quote

        return (f"postgresql://{quote(self.user, safe='')}:{quote(self.password, safe='')}"
                f"@{self.host}:{self.port}/{db or self.db}")


def container_name() -> str:
    name = (os.environ.get("DOMOVOI_PG_CONTAINER") or DEFAULT_CONTAINER).strip()
    return name if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name) else DEFAULT_CONTAINER


def _container_running(name: str) -> bool:
    if not shutil.which("docker"):
        return False
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and r.stdout.strip() == "true"


class Pg:
    """How this server reaches its database's dump and restore tools."""

    def __init__(self, target: Target, container: str | None = None) -> None:
        self.t = target
        self.container = container if container is not None else container_name()
        self._mode: str | None = None

    @classmethod
    def for_settings(cls) -> "Pg":
        from domovoi.config import settings

        return cls(Target.from_url(settings.database_url))

    def mode(self) -> str:
        if self._mode is None:
            if self.container and _container_running(self.container):
                self._mode = "docker"
            elif shutil.which("pg_dump") and shutil.which("pg_restore"):
                self._mode = "local"
            else:
                raise PgError("this server can't reach the database's backup tool "
                              f"(no running {self.container} container and no pg_dump)")
        return self._mode

    def _cmd(self, tool: str, args: list[str], *, stdin: bool = False) -> tuple[list[str], dict | None]:
        if self.mode() == "docker":
            return ["docker", "exec", *(["-i"] if stdin else []), self.container, tool,
                    "-U", self.t.user, *args], None
        env = dict(os.environ)
        env.update(PGPASSWORD=self.t.password, PGHOST=self.t.host, PGPORT=str(self.t.port), PGUSER=self.t.user)
        return [tool, *args], env

    def _run(self, cmd: list[str], env: dict | None, *, stdin_path: Path | None = None,
             stdout_path: Path | None = None, cancelled: Callable[[], bool] | None = None,
             what: str) -> None:
        fin = open(stdin_path, "rb") if stdin_path else subprocess.DEVNULL
        fout = open(stdout_path, "wb") if stdout_path else subprocess.DEVNULL
        try:
            proc = subprocess.Popen(cmd, stdin=fin, stdout=fout, stderr=subprocess.PIPE, env=env)
            while True:
                try:
                    _, err = proc.communicate(timeout=1.0)
                    break
                except subprocess.TimeoutExpired:
                    if cancelled is not None and cancelled():
                        proc.kill()
                        proc.communicate()
                        raise PgError("stopped")
        finally:
            if stdin_path:
                fin.close()  # type: ignore[union-attr]
            if stdout_path:
                fout.close()  # type: ignore[union-attr]
        if proc.returncode != 0:
            # The tool's own last line helps an admin; it never holds the
            # password (passed in the environment, or not at all).
            lines = (err or b"").decode("utf-8", "replace").strip().splitlines()
            said = [ln for ln in lines if "error:" in ln.lower() or ln.startswith("ERROR")] or lines[-1:] or [""]
            raise PgError(f"{what} failed: {said[0].strip()[:200]}".rstrip(": "))

    # ─── dump ─────────────────────────────────────────────────────────────

    def dump(self, out: Path, cancelled: Callable[[], bool] | None = None) -> int:
        """``pg_dump -Fc`` of the house database into ``out``; its size.
        On failure ``out`` is removed."""
        cmd, env = self._cmd("pg_dump", ["-Fc", "-d", self.t.db])
        try:
            self._run(cmd, env, stdout_path=out, cancelled=cancelled, what="the database dump")
            size = out.stat().st_size
            if size == 0:
                raise PgError("the database dump came out empty")
            self.check_dump(out)
            return size
        except BaseException:
            out.unlink(missing_ok=True)
            raise

    def check_dump(self, path: Path) -> None:
        """Whether pg_restore can read ``path`` (its table of contents)."""
        cmd, env = self._cmd("pg_restore", ["--list"], stdin=True)
        self._run(cmd, env, stdin_path=path, what="reading the database dump")

    def database_bytes(self) -> int | None:
        async def go() -> int:
            import asyncpg

            c = await asyncpg.connect(self.t.dsn(), timeout=10)
            try:
                return int(await c.fetchval("SELECT pg_database_size(current_database())"))
            finally:
                await c.close()

        try:
            return _run_async(go())
        except Exception:  # noqa: BLE001 - an estimate, best effort
            return None

    # ─── restore ──────────────────────────────────────────────────────────

    def restore_into_new(self, dump: Path, cancelled: Callable[[], bool] | None = None) -> str:
        """Restore ``dump`` into a fresh database; its name. Nothing live
        is touched; on failure the fresh database is dropped."""
        name = f"{self.t.db}_restore_{time.strftime('%Y%m%d%H%M%S', time.gmtime())}"[:63]
        self._admin_sql([f'DROP DATABASE IF EXISTS "{name}"', f'CREATE DATABASE "{name}" OWNER "{self.t.user}"'])
        try:
            cmd, env = self._cmd("pg_restore", ["-d", name, "--single-transaction", "--exit-on-error",
                                                "--no-owner", "--no-privileges"], stdin=True)
            self._run(cmd, env, stdin_path=dump, cancelled=cancelled, what="restoring the database")
        except BaseException:
            self.drop(name)
            raise
        return name

    def drop(self, name: str) -> None:
        if _IDENT.match(name) and name != self.t.db:
            try:
                self._admin_sql([f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'])
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass

    def swap_in(self, restored: str) -> str:
        """Put database ``restored`` in the live one's place; the name the
        replaced database is kept under. Older kept copies are dropped."""
        if not _IDENT.match(restored):
            raise PgError("bad database name")
        db = self.t.db
        old = f"{db}_before_restore_{time.strftime('%Y%m%d%H%M%S', time.gmtime())}"[:63]
        # A request can open a new connection between the terminate and the
        # rename ("being accessed by other users"); nothing has changed
        # then, so it is simply tried again.
        for attempt in range(6):
            try:
                self._admin_sql([
                    f"SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '{db}' AND pid <> pg_backend_pid()",
                    f'ALTER DATABASE "{db}" RENAME TO "{old}"',
                    f'ALTER DATABASE "{restored}" RENAME TO "{db}"',
                ], rollback_rename=(old, db))
                break
            except PgError:
                if attempt == 5:
                    raise
                time.sleep(0.5)
        self._prune_before_restore(keep=old)
        return old

    def _prune_before_restore(self, keep: str) -> None:
        async def go() -> list[str]:
            import asyncpg

            c = await asyncpg.connect(self.t.dsn("postgres"), timeout=10)
            try:
                rows = await c.fetch("SELECT datname FROM pg_database WHERE datname LIKE $1",
                                     f"{self.t.db}_before_restore_%")
                return [r["datname"] for r in rows]
            finally:
                await c.close()

        try:
            for name in _run_async(go()):
                if name != keep and re.fullmatch(re.escape(self.t.db) + r"_before_restore_\d{14}", name):
                    self.drop(name)
        except Exception:  # noqa: BLE001 - a kept copy too many is harmless
            pass

    def _admin_sql(self, statements: list[str], rollback_rename: tuple[str, str] | None = None) -> None:
        async def go() -> None:
            import asyncpg

            c = await asyncpg.connect(self.t.dsn("postgres"), timeout=15)
            try:
                done_rename = False
                for i, sql in enumerate(statements):
                    try:
                        await c.execute(sql)
                        if rollback_rename and sql.startswith("ALTER DATABASE") and not done_rename:
                            done_rename = True
                    except Exception:
                        if rollback_rename and done_rename:
                            # The live database was renamed but the restored
                            # one couldn't take its name: put it back.
                            old, db = rollback_rename
                            await c.execute(f'ALTER DATABASE "{old}" RENAME TO "{db}"')
                        raise
            finally:
                await c.close()

        try:
            _run_async(go())
        except PgError:
            raise
        except Exception as e:  # noqa: BLE001
            raise PgError(f"the database couldn't be changed ({type(e).__name__})") from None

    def applied_migrations(self, db: str | None = None) -> list[int] | None:
        """The whole-number Flyway versions applied in ``db`` (None: no
        Flyway history there)."""
        async def go() -> list[int] | None:
            import asyncpg

            c = await asyncpg.connect(self.t.dsn(db), timeout=10)
            try:
                exists = await c.fetchval("SELECT to_regclass('public.flyway_schema_history') IS NOT NULL")
                if not exists:
                    return None
                rows = await c.fetch("SELECT DISTINCT version FROM flyway_schema_history "
                                     "WHERE success AND version IS NOT NULL")
                return sorted(int(r["version"]) for r in rows if str(r["version"]).isdigit())
            finally:
                await c.close()

        return _run_async(go())


def _run_async(coro):
    """Run ``coro`` to completion from a worker thread (the job's), on a
    loop of its own."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    raise RuntimeError("call from a worker thread, not the event loop")
