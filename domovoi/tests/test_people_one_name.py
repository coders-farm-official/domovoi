"""One name, one person, whatever its case (1.6.0, from the calls test round).

Two people whose names differ only by case ("Joe" and "joe") can never be
called by voice: "say their full name" can't tell them apart. So every path
that adds or renames a person goes through ``PeopleRepository.create`` /
``rename``, which compare names by ``PeopleRepository.name_key`` (NFC,
Unicode case folding, spacing) and refuse a name another person has with
one plain message. A house that already has such a pair keeps working.
"""

from __future__ import annotations

import unicodedata

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from domovoi.db.repositories import NameTaken, PeopleRepository, name_taken_text
from domovoi.db.session import session_scope
from domovoi.tests.conftest import requires_db

KEY = PeopleRepository.name_key


def test_names_compare_without_case_and_with_unicode_folding():
    assert KEY("Joe") == KEY("joe") == KEY("  JOE ")
    assert KEY("Mary  Ann") == KEY("mary ann")
    assert KEY("Straße") == KEY("STRASSE")
    composed = unicodedata.normalize("NFC", "Zoë")
    decomposed = unicodedata.normalize("NFD", "Zoë")
    assert composed != decomposed and KEY(composed) == KEY(decomposed) == KEY("ZOË")
    assert KEY("Joe") != KEY("Joel")
    assert name_taken_text("Joe") == ("There's already someone called Joe. Add a last initial or a nickname "
                                      "to tell them apart.")


async def _people(s) -> list[tuple[int, str]]:
    return [(int(r[0]), r[1]) for r in (await s.execute(text("SELECT id, name FROM people ORDER BY id"))).all()]


@requires_db
async def test_adding_a_person_refuses_a_name_someone_has(db_session):
    s = db_session
    repo = PeopleRepository(s)
    joe = await repo.create(name="Joe")
    for same in ("joe", "JOE", " Joe "):
        with pytest.raises(NameTaken) as e:
            await repo.create(name=same)
        assert str(e.value) == name_taken_text("Joe")
    zoe = await repo.create(name=unicodedata.normalize("NFC", "Zoë"))
    with pytest.raises(NameTaken):
        await repo.create(name=unicodedata.normalize("NFD", "ZOË"))
    await repo.create(name="Joe Smith")                       # a last name: fine
    await repo.create(name="Joe Jr")                          # a suffix: fine
    await repo.create(name="Amber B")
    await repo.create(name="Amber C")                         # a last initial: fine
    assert [n for _, n in await _people(s)] == ["Joe", unicodedata.normalize("NFC", "Zoë"), "Joe Smith", "Joe Jr",
                                                "Amber B", "Amber C"]
    # Only an identical full name is refused.
    with pytest.raises(NameTaken):
        await repo.create(name="amber  b")
    assert [pid for pid, _ in await repo.find_by_name("jOE")] == [joe]
    assert [pid for pid, _ in await repo.find_by_name(unicodedata.normalize("NFD", "zoë"))] == [zoe]


@requires_db
async def test_renaming_refuses_a_name_someone_else_has_with_the_plain_message(db_session):
    from web.backend.api.people import rename_person
    from web.backend.schemas import PersonRename

    s = db_session
    repo = PeopleRepository(s)
    joe = await repo.create(name="Joe")
    sam = await repo.create(name="Sam")
    await s.commit()
    with pytest.raises(HTTPException) as e:
        await rename_person(sam, PersonRename(name="joe"))
    assert e.value.status_code == 409
    assert e.value.detail == name_taken_text("Joe")
    # A person's own name in other capitals is fine.
    async with session_scope() as s2:
        assert await PeopleRepository(s2).rename(joe, "JOE") == "renamed"


@requires_db
async def test_a_face_named_in_other_capitals_is_the_same_person(db_session):
    from domovoi.media_understanding import faces

    s = db_session
    joe = await PeopleRepository(s).create(name="Joe")
    assert await faces.person_for_name(s, "joe") == joe
    new = await faces.person_for_name(s, "Robin")
    assert new != joe and len(await _people(s)) == 2


@requires_db
async def test_a_house_that_already_has_a_pair_keeps_working(db_session):
    """A pair from before the rule stays as it is; it can be told apart by
    renaming one, and nothing can add a third."""
    s = db_session
    await s.execute(text("INSERT INTO people (name) VALUES ('Joe'), ('joe')"))
    repo = PeopleRepository(s)
    pair = await repo.find_by_name("JOE")
    assert [n for _, n in pair] == ["Joe", "joe"]
    with pytest.raises(NameTaken):
        await repo.create(name="Joe")
    assert await repo.rename(pair[1][0], "Joe Junior") == "renamed"
    assert [n for _, n in await repo.find_by_name("joe")] == ["Joe"]


def test_every_path_that_names_a_person_goes_through_the_repository():
    """No other code inserts a person or sets a person's name directly."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    hits = []
    for base in ("domovoi", "web/backend"):
        for f in (root / base).rglob("*.py"):
            if "tests" in f.parts:
                continue
            src = f.read_text(encoding="utf-8")
            if re.search(r"INSERT INTO people\b|UPDATE people SET name\b", src):
                hits.append(f.relative_to(root).as_posix())
    assert hits == ["domovoi/db/repositories.py"], hits


@requires_db
async def test_the_people_page_counts_namesakes_as_the_rule_compares(db_session):
    from web.backend.api.people import _namesake_counts

    s = db_session
    await s.execute(text("INSERT INTO people (name) VALUES ('Joe'), ('joe'), ('Joe Jr'), ('Straße'), ('STRASSE')"))
    ids = {n: pid for pid, n in await _people(s)}
    counts = await _namesake_counts(s)
    assert counts[ids["Joe"]] == counts[ids["joe"]] == 1
    assert counts[ids["Joe Jr"]] == 0
    assert counts[ids["Straße"]] == counts[ids["STRASSE"]] == 1


@requires_db
async def test_my_name_is_as_speech_says_it_finds_the_household_spelling(db_session):
    """Voice ID's "my name is …" (and so its "Is that you?"): "Amber Bee" is
    the household's Amber B, "Joe Junior" its Joe Jr; an unknown name stays."""
    from domovoi.handlers.voice_profile import VoiceProfileHandler

    s = db_session
    repo = PeopleRepository(s)
    await repo.create(name="Amber B")
    await repo.create(name="Joe Jr")
    h = VoiceProfileHandler()
    assert await h._known_spelling("Amber Bee", s) == "Amber B"
    assert await h._known_spelling("Joe Junior", s) == "Joe Jr"
    assert await h._known_spelling("Wren", s) == "Wren"
    assert [n for _, n in await repo.find_spoken("amber b.")] == ["Amber B"]


@requires_db
async def test_my_name_is_uses_the_stored_name_for_someone_known_and_keeps_a_new_name(db_session):
    """Testing 2026-12-07: "My name is Amber Bee" greets Amber B (the stored
    name) when she exists; a name nobody has stays as said."""
    from domovoi.handlers.voice_profile import VoiceProfileHandler

    s = db_session
    repo = PeopleRepository(s)
    await repo.create(name="Amber B")
    await repo.create(name="Joe Jr")
    h = VoiceProfileHandler()
    assert await h._stored_form("Amber Bee", s) == "Amber B"
    assert await h._stored_form("Amberby", s) == "Amber B"
    assert await h._stored_form("Joe Junior", s) == "Joe Jr"
    assert await h._stored_form("Jojr", s) == "Joe Jr"
    assert await h._stored_form("Wren Bee", s) == "Wren Bee"       # new: as said
    assert await h._stored_form("Amber Bee", None) == "Amber Bee"
