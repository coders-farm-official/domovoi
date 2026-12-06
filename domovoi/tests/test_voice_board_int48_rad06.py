"""Two voice-board findings on main (2026-12-04).

* INT-48: "make a list" answered "Made your a list." and made a list
  called "a" (the name pattern took the article); "make a list called"
  fell through to the model. A list command with no name asks "What should
  I call the list?" and parks it (ask_detail): the next turn is the name,
  "never mind" drops it. A name that is only an article or "new" is none.
* RAD-06: after "stop", "what's playing" still said "This is Hearth FM by
  HRTH.": MPD keeps its current song after a stop. Stopped, it says
  nothing is playing and what the last thing was.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import text

from domovoi.clients import mpd as mpd_module
from domovoi.handlers import lists as lh
from domovoi.handlers.base import as_fast_path
from domovoi.handlers.music import MusicHandler
from domovoi.models import Context
from domovoi.tests.conftest import fast_path_winner, requires_db

BARE = ["make a list", "make a new list", "make a list called", "create a list", "add a list",
        "add a new list", "start a list", "make me a list", "set up a list", "create a new list named"]


@pytest.mark.parametrize("said", BARE)
def test_a_list_command_with_no_name_is_ours(said) -> None:
    assert fast_path_winner(said) == "lists", said


@pytest.mark.parametrize("name", ["a", "new", "a new", "the", "my"])
def test_an_article_alone_is_no_name(name) -> None:
    assert lh._NO_NAME_RE.match(name)


@pytest.fixture
def parked(monkeypatch):
    calls: list[dict] = []

    async def request_confirmation(session, session_id, *, kind, handler, prompt=None, data=None):
        calls.append({"kind": kind, "prompt": prompt, **(data or {})})

    import domovoi.confirmations as confirmations

    monkeypatch.setattr(confirmations, "request_confirmation", request_confirmation)
    return calls


async def _run(said, ctx, session):
    from domovoi.router import run_fast_path

    h = lh.ListsHandler()
    for entry in h.fast_paths:
        fp = as_fast_path(entry)
        m = fp.pattern.match(said)
        if m:
            r = await run_fast_path(h, fp, m, ctx, session)
            if r is not None:
                return h, r
    raise AssertionError(f"no fast path answered {said!r}")


async def _lists(session) -> list[str]:
    return [r[0] for r in (await session.execute(text("SELECT name FROM lists ORDER BY id"))).all()]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["make a list", "make a new list", "make a list called", "add a list"])
async def test_make_a_list_asks_its_name_and_the_next_turn_is_it(db_session, parked, said) -> None:
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True)
    h, r = await _run(said, ctx, db_session)
    assert r.text.startswith(lh.NAME_WHAT_TEXT) and r.expect_followup, r.text
    assert await _lists(db_session) == []                       # no list called "a"
    assert parked and parked[0]["kind"] == lh.NAME_WHAT_KIND
    made = await h.handle_choice_reply(lh.NAME_WHAT_KIND, parked[0], "camping", ctx, db_session)
    await db_session.commit()
    assert made.text == "Made your camping list."
    assert [n.lower() for n in await _lists(db_session)] == ["camping"]


@requires_db
@pytest.mark.asyncio
async def test_never_mind_makes_no_list(db_session, parked) -> None:
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True)
    h, _ = await _run("make a list", ctx, db_session)
    r = await h.handle_choice_reply(lh.NAME_WHAT_KIND, parked[0], "never mind", ctx, db_session)
    assert r.text == "Okay." and await _lists(db_session) == []


@requires_db
@pytest.mark.asyncio
async def test_a_named_list_is_still_made_at_once(db_session, parked) -> None:
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True)
    _, r = await _run("make a list called groceries", ctx, db_session)
    await db_session.commit()
    assert r.text == "Made your groceries list." and parked == []


# ─── RAD-06 ───────────────────────────────────────────────────────────────


class _RealishMPD:
    """MPD as it really is: currentsong keeps the last song after a stop."""

    def __init__(self, state: str) -> None:
        self._state = state

    async def current_song(self):
        return {"title": "Hearth FM", "artist": "HRTH"}

    async def state(self) -> str:
        return self._state


def _ctx() -> Context:
    return Context(session_id=None, room_id="kitchen", online=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "said"), [
    ("stop", "Nothing is playing right now. The last thing was Hearth FM by HRTH."),
    ("play", "This is Hearth FM by HRTH."),
    ("pause", "This is Hearth FM by HRTH."),
])
async def test_whats_playing_after_stop_says_nothing_is(monkeypatch, state, said) -> None:
    monkeypatch.setattr(mpd_module, "_clients", {"kitchen": _RealishMPD(state)})
    r = await MusicHandler()._now_playing(_ctx())
    assert r.text == said
