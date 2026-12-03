"""The default wake greetings the house voice can say (issue #105).

"Mm-hmm?" came out garbled, so V095 deletes it from every house. These tests
read the migrations as text and need no database.
"""

from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"


def _sql(name: str) -> str:
    return (MIGRATIONS / name).read_text(encoding="utf-8")


def test_v095_deletes_mmhmm_everywhere():
    body = _sql("V095__drop_mmhmm_greeting.sql")
    statements = [s.strip() for s in re.sub(r"--[^\n]*", "", body).split(";") if s.strip()]
    assert statements == ["DELETE FROM client_greetings WHERE text = 'Mm-hmm?'"]


def test_no_later_migration_adds_it_back():
    for path in sorted(MIGRATIONS.glob("V*.sql")):
        version = int(path.name[1:].split("__", 1)[0])
        if version <= 94:
            continue
        text = path.read_text(encoding="utf-8").lower()
        assert "mm-hmm" not in text, f"{path.name} mentions the retired greeting"
