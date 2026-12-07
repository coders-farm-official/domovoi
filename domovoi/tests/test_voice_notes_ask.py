"""A note command with nothing to note asks for it (UTIL-09, 2026-12-04).

"jot down" on its own answered "Got it." and saved a note reading "down":
_ADD_RE's optional " down" backtracked and the particle became the body.
The same trap saved "this" ("note this"), "that" ("note that"), "down"
("jot this down", "write that down", "write down"), "it down" ("write it
down") and "a note" ("save a note"); "take a note" / "make a note" never
reached the notes at all.

Now the command alone asks "What should I note down?" and parks the
question (ask_detail): the next turn is the note, "never mind" drops it,
a bare yes asks again. A body made only of the command's own words is no
note. Real notes, "take a note: …" among them, are kept as said.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import text

from domovoi.handlers import voice_notes as vn
from domovoi.handlers.base import as_fast_path
from domovoi.models import Context
from domovoi.tests.conftest import fast_path_winner, requires_db

BARE = ["jot down", "jot this down", "write that down", "write down", "write it down",
        "note this", "note that", "save a note", "take a note", "make a note",
        "jot down please", "take a note for me"]


@pytest.mark.parametrize("said", BARE)
def test_the_command_alone_is_ours_and_asks(said) -> None:
    assert fast_path_winner(said) == "voice_notes", said
    assert vn._ASK_NOTE_RE.match(said), said


@pytest.mark.parametrize(("said", "body"), [
    ("jot down buy milk", "buy milk"),
    ("note that the filter is dirty", "the filter is dirty"),
    ("take a note: call mom on sunday", "call mom on sunday"),
    ("make a note of the wifi password change", "the wifi password change"),
    ("write down that the plumber comes at 9", "the plumber comes at 9"),
])
def test_real_notes_keep_their_words(said, body) -> None:
    assert not vn._ASK_NOTE_RE.match(said)
    m = vn._ADD_RE.match(said)
    assert m and vn._strip_leading_filler(m.group("body")) == body


@pytest.mark.parametrize("body", ["down", "that down", "it down", "a note", "this", "that"])
def test_a_body_of_only_the_commands_own_words_is_no_note(body) -> None:
    assert vn._PARTICLES_RE.match(body)


def test_write_me_a_poem_is_still_not_a_note() -> None:
    assert fast_path_winner("write me a poem") != "voice_notes"


@pytest.fixture
def parked(monkeypatch):
    calls: list[dict] = []

    async def request_confirmation(session, session_id, *, kind, handler, prompt=None, data=None):
        calls.append({"kind": kind, "prompt": prompt, **(data or {})})

    import domovoi.confirmations as confirmations

    monkeypatch.setattr(confirmations, "request_confirmation", request_confirmation)
    return calls


async def _run(said: str, ctx, session):
    h = vn.VoiceNotesHandler()
    for entry in h.fast_paths:
        fp = as_fast_path(entry)
        m = fp.pattern.match(said)
        if m:
            from domovoi.router import run_fast_path

            return h, await run_fast_path(h, fp, m, ctx, session)
    raise AssertionError(f"no fast path took {said!r}")


async def _notes(session) -> list[str]:
    return [r[0] for r in (await session.execute(text("SELECT text FROM voice_notes ORDER BY id"))).all()]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["jot down", "write that down", "save a note", "take a note"])
async def test_jot_down_asks_and_the_next_turn_is_the_note(db_session, parked, said) -> None:
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True)
    h, r = await _run(said, ctx, db_session)
    assert r.text.startswith(vn.ASK_NOTE_TEXT) and r.expect_followup
    assert await _notes(db_session) == []                      # nothing saved yet
    assert parked and parked[0]["kind"] == vn.ASK_NOTE_KIND
    reply = await h.handle_choice_reply(vn.ASK_NOTE_KIND, parked[0], "buy milk and eggs", ctx, db_session)
    await db_session.commit()
    assert reply.text == "Got it."
    assert await _notes(db_session) == ["buy milk and eggs"]


@requires_db
@pytest.mark.asyncio
async def test_never_mind_drops_the_question(db_session, parked) -> None:
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True)
    h, _ = await _run("jot down", ctx, db_session)
    reply = await h.handle_choice_reply(vn.ASK_NOTE_KIND, parked[0], "never mind", ctx, db_session)
    assert reply.text == "Okay." and await _notes(db_session) == []


@requires_db
@pytest.mark.asyncio
async def test_the_model_asking_with_only_a_particle_asks_too(db_session, parked) -> None:
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True)
    r = await vn.VoiceNotesHandler().execute_from_tool({"action": "add", "body": "down"}, ctx, db_session)
    assert r.text.startswith(vn.ASK_NOTE_TEXT) and await _notes(db_session) == []
