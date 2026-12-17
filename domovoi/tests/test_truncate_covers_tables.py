"""Every table the tests write to is emptied between tests: listed in
conftest.TABLES_TO_TRUNCATE, or reached from a listed one by a foreign key
(the TRUNCATE ... CASCADE). CI on ce87abe32: friend_houses_goodbyes was
neither, so a goodbye one test left behind made another test's friend
statement clash (test_pq_hybrid_db)."""

from __future__ import annotations

import re
from pathlib import Path

from domovoi.tests.conftest import TABLES_TO_TRUNCATE

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"
_CREATE = re.compile(r"CREATE TABLE (?:IF NOT EXISTS )?([a-z_0-9]+)\s*\((.*?)\);", re.S)
_REF = re.compile(r"REFERENCES ([a-z_0-9]+)")


def _tables() -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for f in sorted(MIGRATIONS.glob("*.sql")):
        for name, body in _CREATE.findall(f.read_text(encoding="utf-8")):
            out.setdefault(name, set()).update(_REF.findall(body))
    return out


def test_every_friend_houses_table_is_emptied_between_tests() -> None:
    tables = _tables()
    reached = set(TABLES_TO_TRUNCATE)
    grew = True
    while grew:                                           # CASCADE: whatever references a reached table
        grew = False
        for name, refs in tables.items():
            if name not in reached and refs & reached:
                reached.add(name)
                grew = True
    missed = sorted(t for t in tables if t.startswith(("friend_houses_", "friend_share")) and t not in reached)
    assert missed == [], f"add to conftest.TABLES_TO_TRUNCATE: {missed}"
