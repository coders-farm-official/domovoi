"""The default wake greetings the house voice can say (issue #105).

"Mm-hmm?" came out garbled, so V095 deletes it from every house; the owner
then retired "Whatcha need?" and "Hiya!" the same way (V108, 2026-12-07),
and "Need something?", "Need a hand?", "You rang?", "Tuned in." and "Yep?"
(V115, 2026-12-08).
These tests read the migrations as text and need no database.
"""

from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"

#: Every retired greeting, with the migration that removes it everywhere.
RETIRED = {"Mm-hmm?": 95, "Whatcha need?": 108, "Hiya!": 108,
           "Need something?": 115, "Need a hand?": 115, "You rang?": 115,
           "Tuned in.": 115, "Yep?": 115}


def _sql(name: str) -> str:
    return (MIGRATIONS / name).read_text(encoding="utf-8")


def _statements(body: str) -> list[str]:
    return [s.strip() for s in re.sub(r"--[^\n]*", "", body).split(";") if s.strip()]


def _version(path: Path) -> int:
    return int(path.name[1:].split("__", 1)[0])


def test_v095_deletes_mmhmm_everywhere():
    assert _statements(_sql("V095__drop_mmhmm_greeting.sql")) == [
        "DELETE FROM client_greetings WHERE text = 'Mm-hmm?'"
    ]


def test_v108_deletes_the_two_greetings_everywhere():
    assert _statements(_sql("V108__drop_two_greetings.sql")) == [
        "DELETE FROM client_greetings WHERE text IN ('Whatcha need?', 'Hiya!')"
    ]


def test_v115_deletes_five_more_everywhere():
    assert _statements(_sql("V115__drop_five_greetings.sql")) == [
        "DELETE FROM client_greetings WHERE text IN ('Need something?', 'Need a hand?', 'You rang?', "
        "'Tuned in.', 'Yep?')"
    ]


def test_yo_stays():
    # Owner, 2026-12-08: "Yo!" is kept.
    assert "Yo!" not in RETIRED


def test_no_later_migration_adds_a_retired_greeting_back():
    for path in sorted(MIGRATIONS.glob("V*.sql")):
        text = path.read_text(encoding="utf-8")
        for greeting, removed_in in RETIRED.items():
            if _version(path) <= removed_in:
                continue
            # Only as SQL text: the greeting in quotes, as an insert or
            # update would write it.
            quoted = "'" + greeting.replace("'", "''") + "'"
            assert quoted.lower() not in text.lower(), (
                f"{path.name} mentions the retired greeting {greeting!r}"
            )
