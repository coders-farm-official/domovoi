"""Answers in natural language to the house's questions (owner, 2026-11-29).

Every yes/no prompt now ends "Say yes or no.", so people answer the way
they talk. One word list reads them (domovoi/asking.py; router._YES_RE /
_NO_RE / _parse_yes_no are it):

* yes: "yeah please", "go for it", "sounds good", "okay", …;
* no: "nah", "no thanks", "never mind", "not now", "cancel", …;
* a yes that takes itself back ("yeah, no", "yes, no wait") is a no;
* a yes or no that also asks for something runs it ("no, what time is
  it");
* an answer that matches nothing, on the open mic right after the
  question, is asked about once more with the cue, then dropped ("Sorry,
  I didn't catch that."); a typed turn, a command or a question is
  routed as usual.

The scan follow-up has its own words (printing._scan_answer). Each prompt
family below gets a natural yes, a natural no, a mixed answer and an
unmatched answer (asked again, then dropped).
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from domovoi import asking
from domovoi.confirmations import PENDING_CONFIRMATION_KEY, request_confirmation
from domovoi.db.repositories import SessionRepository
from domovoi.early_commit import early_commit_for
from domovoi.handlers import HANDLER_BY_NAME
from domovoi.models import Context, Intent, Response
from domovoi.router import _parse_yes_no, route
from domovoi.tests.conftest import requires_db

YES = ("yes", "yeah", "yep", "sure", "go ahead", "do it", "yeah please", "yes please", "sounds good",
       "ok", "okay", "please do", "go for it")
NO = ("no", "nope", "nah", "no thanks", "never mind", "don't", "cancel", "stop", "not now", "forget it")
MIXED = ("yeah, no", "yes, no wait", "yeah no", "sure, wait, no")


# ─── The word list (pure) ───────────────────────────────────────────────────


@pytest.mark.parametrize("said", YES)
def test_natural_yes(said: str) -> None:
    assert asking.parse_yes_no(said) is True and _parse_yes_no(said) is True, said
    assert asking.COMPLETE_YES_RE.match(said) and asking.COMPLETE_ANSWER_RE.match(said), said


@pytest.mark.parametrize("said", NO)
def test_natural_no(said: str) -> None:
    assert asking.parse_yes_no(said) is False and _parse_yes_no(said) is False, said
    assert asking.COMPLETE_NO_RE.match(said) and asking.COMPLETE_ANSWER_RE.match(said), said


@pytest.mark.parametrize("said", MIXED)
def test_a_yes_that_takes_itself_back_is_a_no(said: str) -> None:
    assert asking.parse_yes_no(said) is False, said
    assert not asking.COMPLETE_YES_RE.match(said), said


@pytest.mark.parametrize("said", [
    "okay set a timer for five minutes", "stop the music", "cancel my alarm", "purple elephant",
    "don't play that", "what time is it",
])
def test_commands_that_start_like_an_answer_are_not_one(said: str) -> None:
    assert asking.parse_yes_no(said) is None, said


def test_sure_why_not_is_still_a_yes() -> None:
    assert asking.parse_yes_no("sure, why not") is True


@pytest.mark.parametrize("said", ["yeah please", "go for it", "nah", "not now", "okay"])
def test_a_whole_natural_answer_commits_early(said: str) -> None:
    pending = {"handler": "lists", "kind": "core.lists_clear"}
    commit = early_commit_for(said, pending=pending)
    assert commit is not None and commit.plan.path == "confirmation", said


@pytest.mark.parametrize(("asked", "again"), [
    ("Your message to Sam says: hi. Should I send it? Say yes or no.",
     "Sorry, I didn't catch that. Should I send it? Say yes or no."),
    ("It's five. By the way, was that you, Priya? Say yes or no.",
     "Sorry, I didn't catch that. Was that you, Priya? Say yes or no."),
    ("Got it. If there's another page, put it on the glass. Should I scan it? Say yes, or say done.",
     "Sorry, I didn't catch that. Should I scan it? Say yes, or say done."),
    ("Sure. How long should the timer be? Say a time, like ten minutes.",
     "Sorry, I didn't catch that. How long should the timer be? Say a time, like ten minutes."),
    ("What should I announce?", "Sorry, I didn't catch that. What should I announce?"),
    (None, "Sorry, I didn't catch that. Say yes or no."),
])
def test_the_question_asked_again(asked: str | None, again: str) -> None:
    assert asking.reask_line(asked) == again


# ─── Printing: the scan follow-up's own words ───────────────────────────────


@pytest.mark.parametrize("said", [
    "done", "no, we're done", "that was it, we're done", "that's all", "nope, finished", "all done",
    "that's the last one", "no more", "no", "nah", "yeah, no",
])
def test_scan_done_words(said: str) -> None:
    from domovoi.handlers.printing import _scan_answer

    assert _scan_answer(said) == "done", said


@pytest.mark.parametrize("said", [
    "yes", "yep", "one more", "there's another", "another", "go", "next", "yeah please", "go ahead",
])
def test_scan_another_page_words(said: str) -> None:
    from domovoi.handlers.printing import _scan_answer

    assert _scan_answer(said) == "more", said


@pytest.mark.parametrize("said", ["purple elephant", "the blue folder"])
def test_scan_unmatched(said: str) -> None:
    from domovoi.handlers.printing import _scan_answer

    assert _scan_answer(said) is None


# ─── Music and radio: the choice reader takes the same words ───────────────


@pytest.mark.parametrize(("said", "action"), [
    ("yeah please", "pick"), ("go for it", "pick"), ("sounds good", "pick"), ("okay", "pick"),
    ("nah", "decline"), ("not now", "decline"), ("no thanks", "decline"),
    ("yeah, no", "decline"), ("yes, no wait", "decline"),
    # Turns of their own, as always: the music stops, the dismissal answers.
    ("stop", "pass"), ("cancel", "pass"), ("never mind", "pass"), ("forget it", "pass"),
])
def test_the_did_you_mean_reader(said: str, action: str) -> None:
    from domovoi.handlers.music_choice import parse_choice_reply
    from domovoi.sdk import choices   # the radio plugin's reader

    assert parse_choice_reply(said, 2).action == action, said
    assert choices.parse_choice_reply(said, 1).action == action, said


# ─── Through the router, per prompt family ──────────────────────────────────

#: (handler, kind, payload, what was said when it asked)
FAMILIES = [
    ("lists", "core.lists_clear", {"list_id": 1, "name": "shopping"},
     "Should I clear all 2 things off your shopping list? Say yes or no."),
    ("friend_houses", "core.friend_houses_send", {"friend_id": 1, "name": "the Smiths", "text": "hi"},
     "Your message to the Smiths says: hi. Should I send it? Say yes or no."),
    ("music_alias", "core.alias_replace", {"alias": "chill", "target": {}, "existing_id": 1},
     "Chill already means Lofi Beats. Should I replace it? Say yes or no."),
    ("playlist", "core.playlist_choice", {"candidates": [{"id": 1, "name": "Road trip"}]},
     "I have 2 playlists matching, like Road trip and Road songs. Should I play Road trip? Say yes or no."),
    ("news", "core.news_fetch", {"subject": "bridges", "count": 3},
     "That means going online to fetch news about bridges. Should I go online? Say yes or no."),
    ("printing", "core.print_confirm", {"doc": "x.pdf", "printer_id": 1},
     "That's 2 pages to the office printer. Should I print it? Say yes or no."),
    ("voice_profile", "core.third_party_intro_confirm", {"name": "Sam"},
     "It's five. By the way, was that Sam? Say yes or no."),
    ("double_check", "core.self_doubt_offer", {"question": "who won", "category": "sports"},
     "Probably them. Should I check that online? Say yes or no."),
    ("memory", "core.pending_memory_offer", {"memory_id": 1, "person_id": None},
     "Nice. By the way, your dog is Rex. Should I remember that? Say yes or no."),
    ("intercom", "core.intercom_tale", {"tale": "a joke", "about": None},
     "I'll say a joke in every room. Should I go ahead? Say yes or no."),
    ("intercom", "core.intercom_confirm", {"room": None, "text": "I'm on my way"},
     "The den isn't connected right now. Should I announce it to every room instead? Say yes or no."),
    ("media_search", "core.media_send", {"q": "beach"},
     "I found 3 photos. Should I send them to your phone? Say yes or no."),
    ("voice", "core.voice_download", {"model_ref": "x", "name": "Linda"},
     "She's about 60 megabytes. Should I download her? Say yes or no."),
]
IDS = [f"{h}:{k}" for h, k, _d, _a in FAMILIES]


class _Room:
    """One room's turns through route(), the follow-up mic open after each."""

    def __init__(self, db) -> None:
        self.db = db
        self.session_id: Any = None

    async def say(self, said: str, *, trigger: str = "followup") -> Response:
        ctx = Context(room_id="kitchen", session_id=self.session_id, online=True, trigger=trigger)
        resp = await route(Intent(transcript=said, room_id="kitchen", session_id=self.session_id), ctx, self.db)
        await self.db.commit()
        self.session_id = resp.session_id
        return resp

    async def park(self, handler: str, kind: str, data: dict, asked: str) -> None:
        repo = SessionRepository(self.db)
        self.session_id = await repo.get_or_create(self.session_id, "kitchen")
        await request_confirmation(self.db, self.session_id, kind=kind, handler=handler,
                                   data={**data, "expires_at": time.time() + 120}, prompt=asked)
        await repo.set_context_key(self.session_id, "last_assistant_response", asked)
        await self.db.commit()

    async def pending(self) -> Any:
        return (await SessionRepository(self.db).get_context(self.session_id) or {}).get(PENDING_CONFIRMATION_KEY)


@pytest.fixture
def answered(monkeypatch):
    """Every family's handle_confirmation, recorded instead of run."""
    calls: list[tuple[str, bool]] = []
    for name in {h for h, _k, _d, _a in FAMILIES}:
        handler = HANDLER_BY_NAME[name]

        async def rec(kind, data, affirmative, ctx, session, _name=name):
            calls.append((_name, affirmative))
            return Response(text="Done." if affirmative else "Okay, I won't.", session_id=ctx.session_id)

        monkeypatch.setattr(handler, "handle_confirmation", rec)
    return calls


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "kind", "data", "asked"), FAMILIES, ids=IDS)
async def test_each_family_takes_natural_answers(db_session, answered, handler, kind, data, asked) -> None:
    room = _Room(db_session)
    for said, expected in (("yeah please", True), ("go for it", True), ("nah", False), ("not now", False),
                           ("yeah, no", False), ("yes, no wait", False)):
        await room.park(handler, kind, data, asked)
        resp = await room.say(said)
        assert answered[-1] == (handler, expected), (said, resp.text)
        assert resp.matched_path == "confirmation" and await room.pending() is None, said


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "kind", "data", "asked"), FAMILIES, ids=IDS)
async def test_each_family_asks_once_more_then_drops(db_session, answered, handler, kind, data, asked) -> None:
    room = _Room(db_session)
    await room.park(handler, kind, data, asked)
    again = await room.say("purple elephant")
    assert again.text == asking.reask_line(asked) and again.text.startswith(asking.DIDNT_CATCH)
    assert again.text.endswith("Say yes or no.") and again.expect_followup is True
    assert (await room.pending())["reasked"] is True and answered == []
    dropped = await room.say("purple elephant")
    assert dropped.text == asking.DIDNT_CATCH and dropped.expect_followup is False
    assert await room.pending() is None and answered == []
    # Asked again, a yes still answers it.
    await room.park(handler, kind, data, asked)
    await room.say("purple elephant")
    yes = await room.say("sounds good")
    assert answered == [(handler, True)] and yes.matched_path == "confirmation"


@requires_db
@pytest.mark.asyncio
async def test_a_command_or_a_question_is_not_asked_about_again(db_session, answered) -> None:
    room = _Room(db_session)
    await room.park(*FAMILIES[0])
    resp = await room.say("what time is it")
    assert resp.matched_handler == "clock" and not resp.text.startswith(asking.DIDNT_CATCH)
    assert answered == []


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", ["typed", "wake_word", "push_to_talk"])
async def test_only_the_open_mic_is_asked_again(db_session, answered, trigger: str) -> None:
    room = _Room(db_session)
    await room.park(*FAMILIES[1])
    resp = await room.say("purple elephant", trigger=trigger)
    assert not (resp.text or "").startswith(asking.DIDNT_CATCH), trigger
    assert answered == []


@requires_db
@pytest.mark.asyncio
async def test_a_no_with_a_command_answers_then_runs_it(db_session, answered) -> None:
    room = _Room(db_session)
    await room.park(*FAMILIES[0])
    resp = await room.say("no, what time is it")
    assert answered == [("lists", False)]
    assert resp.text.startswith("Okay, I won't.") and resp.matched_handler == "clock", resp.text


@requires_db
@pytest.mark.asyncio
async def test_a_yes_that_names_the_same_command_is_the_answer_alone(db_session, answered) -> None:
    """ "yes, print it" to "Should I print it?" prints once."""
    room = _Room(db_session)
    await room.park(*FAMILIES[5])
    resp = await room.say("yes, print it")
    assert answered == [("printing", True)] and resp.text == "Done."


# ─── Choice families: their own readers, the same words ─────────────────────


@requires_db
@pytest.mark.asyncio
async def test_timer_how_long(db_session) -> None:
    """A how-long answer is unchanged; a natural no drops it; an
    unmatched answer is asked again, then dropped."""
    from sqlalchemy import text

    await db_session.execute(text("DELETE FROM timers"))
    await db_session.commit()
    room = _Room(db_session)
    asked = await room.say("set a timer", trigger="wake_word")
    assert asked.text == "Sure. How long should the timer be? Say a time, like ten minutes."
    assert (await room.say("five minutes")).text == "Timer set for 5 minutes."
    for said in ("nah", "not now", "yeah, no"):
        await room.say("set a timer", trigger="wake_word")
        assert (await room.say(said)).text == "Okay.", said
    await room.say("set a timer", trigger="wake_word")
    assert (await room.say("yeah please")).text == asked.text   # a bare yes asks again
    await room.say("set a timer", trigger="wake_word")
    again = await room.say("purple elephant")
    assert again.text == "Sorry, I didn't catch that. How long should the timer be? Say a time, like ten minutes."
    assert (await room.say("purple elephant")).text == asking.DIDNT_CATCH
    await db_session.execute(text("DELETE FROM timers"))
    await db_session.commit()


@requires_db
@pytest.mark.asyncio
async def test_printing_scan_more(db_session, monkeypatch) -> None:
    printing = HANDLER_BY_NAME["printing"]
    seen: list[str] = []

    async def done(data, ctx, session):
        seen.append("done")
        return Response(text="Saved.", session_id=ctx.session_id)

    async def more(data, ctx, session):
        seen.append("more")
        return Response(text="Scanned.", session_id=ctx.session_id)

    monkeypatch.setattr(printing, "_scan_done", done)
    monkeypatch.setattr(printing, "_scan_more", more)
    asked = "Got it. If there's another page, put it on the glass. Should I scan it? Say yes, or say done."
    room = _Room(db_session)
    for said, expected in (("one more", "more"), ("there's another", "more"), ("yep", "more"),
                           ("no, we're done", "done"), ("nope, finished", "done"),
                           ("that was it, we're done", "done"), ("yeah, no", "done")):
        await room.park("printing", "core.scan_more", {"scan": "s1"}, asked)
        await room.say(said)
        assert seen[-1] == expected, said
    seen.clear()
    await room.park("printing", "core.scan_more", {"scan": "s1"}, asked)
    again = await room.say("purple elephant")
    assert again.text == "Sorry, I didn't catch that. Should I scan it? Say yes, or say done."
    assert (await room.say("purple elephant")).text == asking.DIDNT_CATCH and seen == []


@requires_db
@pytest.mark.asyncio
async def test_documents_should_i_go_on(db_session, monkeypatch) -> None:
    documents = HANDLER_BY_NAME["documents"]
    seen: list[str] = []

    async def state(session, ctx, key):
        return {"rel": "lease.pdf", "title": "Lease", "pos": 10, "last": 0}

    async def resume(state_, ctx, session, *, at=None):
        seen.append("more")
        return Response(text="Clause 2.", session_id=ctx.session_id)

    async def noop(*a, **kw):
        return None

    monkeypatch.setattr(documents, "_get", state)
    monkeypatch.setattr(documents, "_set", noop)
    monkeypatch.setattr(documents, "_resume", resume)
    asked = "Clause 1. There's about 3 minutes more. Should I go on? Say yes or no."
    room = _Room(db_session)
    for said, expected in (("yeah please", "more"), ("go for it", "more"), ("nah", "pause"),
                           ("not now", "pause"), ("yeah, no", "pause")):
        await room.park("documents", "core.doc_more", {}, asked)
        resp = await room.say(said)
        got = seen.pop() if seen else ("pause" if "continue reading" in resp.text else resp.text)
        assert got == expected, (said, resp.text)
    await room.park("documents", "core.doc_more", {}, asked)
    again = await room.say("purple elephant")
    assert again.text == "Sorry, I didn't catch that. Should I go on? Say yes or no."
    assert (await room.say("purple elephant")).text == asking.DIDNT_CATCH
